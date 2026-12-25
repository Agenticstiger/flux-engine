---
title: "Stream a simulation into Kafka"
description: "Send a run's streams to Kafka topics with fluxsim run --sink kafka: keyed by entity, with event time in the record timestamp, a history's changes as Debezium records, registry schemas, exactly-once delivery, optional pacing, and a gate on who may read them."
---

# Stream a simulation into Kafka

Use this page to put a run's streams on Kafka in the shape Kafka consumers expect: records keyed by their entity, event time in the record timestamp, a history's changes as change-data-capture records, values in the registry's schemas, and no duplicates when a delivery is retried. `fluxsim apply` takes the same `--sink` and `--sink-opt`, and with `--run-id` it sends the streams from the run directory's own files after checking each one against the receipt.

The stream's `outputDigest` does not change when you add the sink. The engine computes it before a sink sees a row, so the sink decides where the rows go and how fast, and nothing about what they are. The design is [ADR 0038](../adr/0038-a-kafka-sink-keys-records-by-entity-delivers-each-stream-exactly-once-and-sends-only-what-its-audience-may-see.md).

## Install what the sink needs

The sink lives behind the `[kafka]` extra, which installs confluent-kafka (the Python client over librdkafka) and its schema registry serializers. Without it the sink refuses with `FLX-3501` and this install line.

```text
pip install 'flux-sim-engine[kafka]'
```

## Start a local broker and registry

Any Kafka 4 cluster and any registry with Confluent's REST API will do. For a trial on one machine, a single broker and a Karapace registry:

```text
docker network create flux-kafka
docker run -d --name kafka --network flux-kafka -p 127.0.0.1:9092:9092 \
  -e KAFKA_NODE_ID=1 -e KAFKA_PROCESS_ROLES=broker,controller \
  -e KAFKA_LISTENERS=INTERNAL://:19092,EXTERNAL://:9092,CONTROLLER://:9093 \
  -e KAFKA_ADVERTISED_LISTENERS=INTERNAL://kafka:19092,EXTERNAL://localhost:9092 \
  -e KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=INTERNAL:PLAINTEXT,EXTERNAL:PLAINTEXT,CONTROLLER:PLAINTEXT \
  -e KAFKA_INTER_BROKER_LISTENER_NAME=INTERNAL -e KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER \
  -e KAFKA_CONTROLLER_QUORUM_VOTERS=1@kafka:9093 \
  -e KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1 -e KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR=1 \
  -e KAFKA_TRANSACTION_STATE_LOG_MIN_ISR=1 \
  apache/kafka:4.4.0
docker run -d --name karapace --network flux-kafka -p 127.0.0.1:8081:8081 \
  -e KARAPACE_BOOTSTRAP_URI=kafka:19092 -e KARAPACE_PORT=8081 -e KARAPACE_HOST=0.0.0.0 \
  -e KARAPACE_ADVERTISED_HOSTNAME=karapace -e KARAPACE_TOPIC_NAME=_schemas \
  -e KARAPACE_GROUP_ID=karapace -e KARAPACE_MASTER_ELIGIBILITY=true \
  ghcr.io/aiven-open/karapace:6.2.4 python3 -m karapace
```

The broker listens twice: `INTERNAL` on port 19092 for the registry, which reaches it by its container name on the network, and `EXTERNAL` on port 9092 for the sink on this machine, which it advertises as `localhost:9092`. One node is also its own controller, and the transaction and offset logs keep one replica each, since a single broker cannot hold more. Check the advertised listeners and the registry's bootstrap address against your own network; the lines above are a sketch for one laptop, not a deployment. Nothing on this page starts either of them for you. `docker rm -f kafka karapace` and `docker network rm flux-kafka` remove them.

## Run a bundle into Kafka

The examples use a device-telemetry bundle like the one in [Project a history](./project-a-history.md): a history `device_version` (natural entity `device_id`) under a parent `site`, its snapshot `device_current`, its change events `device_change` (columns `event_id`, `device_id`, `op`, `changed_at`, `recorded_at`, `before_firmware`, `after_firmware`), its periodic rows `device_month`, and a table `reading`. Name the sink and the bootstrap servers with `--sink kafka:HOST:PORT[,HOST:PORT...]`, and say who will read the topics:

```text
fluxsim run . --profile ../devices.profile.json --sink kafka:localhost:9092 --sink-opt audience=internal
```

The bundle must pin a privacy profile (or declare a generator plugin), or the run has no grade and the sink refuses every stream (see the audience gate below). The Simulation pins it under its extension block:

```text
extensions:
  com.agentics.flux/1:
    profile:
      digest: sha256:7716a97db17142ffc32bb0f76a69f8906aea29cf844a801eed1c6d078a170298
```

Replace the digest with the one of your own profile. The profile file itself is passed with `--profile` and lives outside the bundle, so a run that pins a profile needs `--profile PATH` too (without it the run stops with `FLX-3109`). The target is the bootstrap servers and nothing else. The sink connects to those brokers and to the registry you name with `registry`, and to nothing else: an address, a topic or a credential written in the contract is never contacted.

Everything that needs no network is checked first: the options when the target is opened, before the run, and then the audience gate and each stream's declarations before any row is sent. A refusal at that point has written nothing.

## Choose the audience

Every Kafka target declares who will read it. There is no default, and a target without `audience` is refused with `FLX-3504`.

| `audience` | Needs a run graded at least | Because |
|---|---|---|
| `internal` | `P1` | the readers work for the data's owner |
| `external` | `P3` | the readers do not, so the numbers must rest on differentially private marginals |

The grades compare in the order of [ADR 0020](../adr/0020-privacy-grades.md): `P5` is below `P1`, which is below `P3`, which is below `P4` and `P0`. A run whose generator plugin states `P5` reaches neither. The engine works the grade out as `apply` reads it, from the run's plan after its binding is checked, with every generator plugin the bundle declares, and hands it to the sink with each stream. Before it does, it checks that the run's `receipt.json` and streams belong to that plan and that the bundle is the plan's. A stream below its audience's minimum, or one the run has no grade for, is refused with `FLX-3512` before anything is contacted. A run that pins no profile and declares no generator plugin has no grade, so it goes to no Kafka target. The message names the grade, the audience and its minimum, and never a value of the data.

An external target is held to a grade worked out from the pinned profile itself, so it needs `--profile PATH`, the profile the Simulation pins, on `run` and on `apply --run-id`. Without it, or with another profile, the stream is refused with `FLX-3512` and the message names `--profile`. `apply` reads `--profile` with `--run-id` only together with `--sink`. The receipt records that grade as `profileGrade`.

```text
fluxsim apply . --run-id RUN_ID --profile ../devices.profile.json --sink kafka:broker-1.example.org:9093 --sink-opt audience=external
```

What the gate trusts is the same as in [ADR 0038](../adr/0038-a-kafka-sink-keys-records-by-entity-delivers-each-stream-exactly-once-and-sends-only-what-its-audience-may-see.md). An internal target trusts the run's bound record: the plan digest, `run-digest.json`, and the receipt and its streams bound to them. An external target is re-derived from the pinned profile. Someone who can rewrite every file of a run directory consistently can still make a run look like another one; for an external target that still needs the pinned profile to grade `P3`.

## Topics and keys

A stream's topic is a prefix and a name. The name is `topic.EXPOSE=NAME`, else the topic the contract binds the expose to when it is bound to Kafka, else the expose id. The prefix is `topic-prefix`, `sim.` by default, and it may not be empty, so a synthetic topic never has the name of the topic the contract declares. With the defaults the bundle's streams go to `sim.device_change`, `sim.device_current` and so on. Two streams of one delivery may not share a topic, and the name must be one Kafka allows (`FLX-3513`).

```text
fluxsim run . --profile ../devices.profile.json --sink kafka:localhost:9092 --sink-opt audience=internal \
  --sink-opt topic-prefix=synthetic. --sink-opt topic.device_change=changes
```

A missing topic is created with the broker's default partitions and replication, or with `partitions` and `replication-factor` when you give them (on a cluster of three brokers or more, three replicas; see [Durability](#durability-on-three-brokers-or-more)), and it keeps every record (`retention.ms=-1` and `retention.bytes=-1`; see [Keep the history](#keep-the-history-topic-retention)). A snapshot's topic is created with `cleanup.policy=compact`. A topic that exists is checked first (`FLX-3514`): its `message.timestamp.type` must be `CreateTime`, since `LogAppendTime` would replace event time with the time of the write, a snapshot's topic must be compacted, the topic of a stream that compaction would shorten must not be, its retention must not delete the stream, and on a cluster of three brokers or more it must keep three replicas.

### Compact a keyed entity stream

`--sink-opt compact.EXPOSE=true` writes a table that holds one row per entity to a compacted topic, where a reader keeps each key's latest value, as a table read from a change stream would. A topic the sink creates gets `cleanup.policy=compact` and keeps every record by time and size; a topic that exists must compact (`compact` or `compact,delete`), else `FLX-3514`, and one that also deletes is held to its retention as below. A key that repeats keeps only its last row on a compacted topic, so what the topic takes depends on the stream:

- **A table** is taken when its key is its whole primary entity: the default key of a table whose primary entity is one column, or a `key.EXPOSE` that names exactly its primary columns (with `key-format=json` for more than one). A table whose rows come from the scenario (it declares no fidelity block, no generator plugin and no reference rows) is refused whatever its key, since nothing keeps a key unique there.
- **A snapshot** is always written to a compacted topic, with one record per entity of its history. Its key must hold every column of that entity, as the default key does, and may hold more columns (with `key-format=json`).
- **An event history** (`history`, `events`, `periods`) is refused whatever its key, since compaction would delete its earlier events.

`compact.EXPOSE=true` on a stream that is not taken is `FLX-3504`, and so is a `key.EXPOSE` that leaves out a column of a snapshot's entity; both stop the delivery before anything is sent. A table or an event history that is not taken, sent to an existing topic that compacts, is `FLX-3514` before a record of that stream is sent. The streams of a run are sent one after another, so an earlier stream may have been delivered by then.

### A topic of one partition

Each partition is read by one consumer of a group, so a large stream on a topic of one partition has one reader. A stream of 1,000,000 rows or more on such a topic is logged as a warning on the `flux_engine.sinks.kafka` logger, naming the topic. For a topic the sink creates, give `partitions=N`; adding partitions to a topic that exists moves keys to other partitions, so do it before its first delivery. The warning refuses nothing and changes no record.

Every record is keyed by its entity, so one entity's records keep their order in one partition. The key of a history's emit and of each of its projections is the history's natural entity; the key of any other expose is its primary entity. `key.EXPOSE=COLUMN[,COLUMN...]` names the columns instead, and an expose with neither is refused with `FLX-3513` naming the option.

| `key-format` | Key bytes |
|---|---|
| `string` (the default) | a one-column key as its rendered text, as Kafka's `StringSerializer` writes it |
| `json` | the key columns as one compact JSON object, in the order `key.EXPOSE` names them, as Debezium's JSON converter writes a key |

A key of several columns needs `json`. A null key value is refused (`FLX-3513`), naming the column and the row's position. The producer uses librdkafka's `murmur2_random` partitioner, so a record lands on the partition a Java producer would choose for the same key bytes and partition count.

## Event time and the broker's limits

The record timestamp is the event's time, set explicitly, in milliseconds since 1970 in UTC (a DATE at its midnight).

| Stream | Timestamp |
|---|---|
| a history's emit | the version's validity start |
| change events | the `date` column |
| snapshot | the validity start of the entity's last version when the snapshot carries it, else the history's `until` |
| periodic rows | the period column |
| any other expose | `timestamp.EXPOSE=COLUMN`, else the contract's `defaultAggTimeDimension`, else its one time dimension |

An expose with no timestamp column is refused with `FLX-3513`, naming `timestamp.EXPOSE`.

A timestamp at or before 1970-01-01T00:00:00Z is refused with `FLX-3514` (a broker refuses a negative one and a producer reads 0 as the current time); run a window that starts after it. A broker also refuses, from Kafka 4.0, a timestamp more than an hour ahead of its clock unless the topic says otherwise, through `message.timestamp.before.max.ms` and `message.timestamp.after.max.ms`. The sink checks every record of a stream against both limits before it sends the first one, and a record outside them refuses the stream with `FLX-3514`. The message names the limit and the remedy: a topic configured for a backfill, or a run window nearer the present. The sink never moves a record's time to fit.

```text
kafka-configs.sh --bootstrap-server localhost:9092 --alter --entity-type topics \
  --entity-name sim.device_change \
  --add-config message.timestamp.before.max.ms=315360000000
```

## Keep the history: topic retention

A broker deletes records by their timestamp, not by when they were written: a log segment goes once the latest record time in it is older than the topic's `retention.ms`, at the broker's next retention check (every 5 minutes by default, `log.retention.check.interval.ms`). The sink writes each record's event time, and a simulated history is usually older than the 7 days a topic keeps by default (`log.retention.hours=168`). On such a topic a history from 2024 is committed in full and gone a few minutes later: 1,000 records read back right after the commit, and none after the next check. A topic with a `retention.bytes` limit also drops a partition's oldest records once its log grows past the limit.

So a history needs a topic that keeps it:

- `retention.ms=-1`, or a `retention.ms` longer than the age of the stream's oldest event plus however long its readers need it, measured from now;
- `retention.bytes=-1`, so no partition loses its oldest records to its size.

The sink holds every topic to that, before it sends:

- **A topic it creates** keeps every record: `retention.ms=-1` and `retention.bytes=-1`. `retention=SECONDS` sets `retention.ms` instead (at least 7200, two hours), for a topic meant to forget; `retention=forever` is the default. Like `partitions`, the option only shapes a topic the sink creates, and a stream it then refuses leaves that topic behind, empty.
- **A topic with a `retention.bytes` limit** is refused with `FLX-3514` before a producer opens, since a stream's size is not known before it is sent.
- **A topic with a `retention.ms` limit** takes a stream whose records all have at least an hour of the limit left when they are sent (the brokers check every 5 minutes by default, and their clocks and yours may differ). Any other stream is refused with `FLX-3514` before its first record is sent. Rows are not in event-time order, so the sink reads all the event times first; for a paced stream it checks each record at the time the pace will send it. The message says that nothing of the stream was sent, or how many of the stream's records the topic holds from an earlier delivery.
- **While a stream is sent** each record is checked once more. One that grew too old since the first check (a send that took very long, a computer that slept) is not sent and stops the stream, and the parts `commit-every` committed before it stay on the topic.
- A compacted topic (`cleanup.policy=compact` without `delete`) deletes nothing by time or size, so neither limit applies to it.
- `retention` applies to the topics that delete. A compacted topic the sink creates (a snapshot's, or one `compact.EXPOSE` names) keeps `retention.ms=-1`, since a topic that only compacts ignores the value: a warning names each such topic, and each receipt says under `retention` the option's milliseconds, the topic's `retention.ms` and whether the topic holds the option's value (`applied`).
- A topic that reports neither value (some stand-ins for Kafka do not) is not refused; the sink logs a warning to the `flux_engine.sinks.kafka` logger instead.

A record inside a topic's `retention.ms` still goes when it ages past it, as the topic's owner chose. The message names the topic, the limit and the remedies: lift the limit on the topic, choose another topic with `topic.EXPOSE`, or run a window nearer the present.

```text
kafka-configs.sh --bootstrap-server localhost:9092 --alter --entity-type topics \
  --entity-name sim.device_change \
  --add-config retention.ms=-1,retention.bytes=-1
```

## Durability on three brokers or more

A committed record is as safe as the replicas that hold it. The producer waits for every replica in sync (`acks=all`, which its idempotence turns on), and the topic's `min.insync.replicas` says how many that must be at least. With one replica, or one in sync, a commit survives only as long as that one broker's disk.

On a cluster whose metadata names three brokers or more, the sink holds every topic to Kafka's usual production floor, before anything is sent:

- **A topic it creates** keeps three replicas of each partition and needs two in sync (`replication-factor=3`, `min.insync.replicas=2`). A larger `replication-factor` is kept; a smaller one is refused with `FLX-3504` before the topic is created.
- **A topic that keeps fewer than three replicas** of a partition, or whose `min.insync.replicas` is below two, is refused with `FLX-3514`. The message names the topic and the value.

A cluster of one or two brokers cannot hold three replicas, so there the sink creates topics as before, with the brokers' default replication or `replication-factor`, and checks neither value. A topic that reports neither value (some stand-ins for Kafka do not) is not refused; the sink logs a warning to the `flux_engine.sinks.kafka` logger instead.

The sink counts the brokers that answer its metadata request. While one broker of three is down it reads two, so a topic it creates then takes the brokers' defaults, and the next run with all three up refuses that topic with `FLX-3514` if it holds fewer than three replicas. A topic it creates always gets `min.insync.replicas=2`, whatever the cluster's default is: pass a larger `replication-factor` to keep more replicas, and raise `min.insync.replicas` on the topic afterwards.

```text
kafka-configs.sh --bootstrap-server broker-1.example.org:9093 --alter --entity-type topics \
  --entity-name sim.device_change --add-config min.insync.replicas=2
```

A topic with too few replicas needs its partitions reassigned (`kafka-reassign-partitions.sh`), or another topic with `topic.EXPOSE`.

## Change events as Debezium records

A history's change events are written in Debezium's envelope, so a consumer that reads a connector's topic reads these.

- `op` is the event's `op` column: `c`, `u` or `d`. An `events` entry without `op` is refused (`FLX-3513`), since nothing else says which change a row is.
- `before` and `after` are records of the history's columns. `before` is null on a `c`, holds the key and the previous values on a `u`, and holds the last version on a `d`. `after` is null on a `d`.
- `ts_ms` is the event's `date`. `source` carries `version`, `connector` (`flux`), `name` (the Simulation's id), `ts_ms` (the change's instant), `snapshot`, `db` (the product) and `table` (the history's emit). Every other event column becomes a field of `source`, and one named like a field `source` already has is refused (`FLX-3513`).
- Each `d` is followed by a tombstone: the same key, a null value and the same timestamp, so a compacted topic drops the key.

A snapshot is the table's first load in the same envelope, with `op` `r`, `before` null, `after` the row, and `source.snapshot` `true` (`last` on its last record), on its compacted topic. The history's emit, periodic rows and every other expose are written as their rows, one record per row. When the contract binds an expose to a Kafka topic with a registry subject, the subject's schema decides the value, and the stream is written as its rows against that subject whatever its role.

## Schemas

Without a registry, a value is the compact JSON of its object, which needs nothing to read: no spaces, text as it is, and the fields in the order the stream declares them (a row's columns in header order; an envelope as `before`, `after`, `source`, `op`, `ts_ms`). With `registry=URL`, values go through confluent-kafka's registry serializers, and there are two cases.

```text
fluxsim run . --profile ../devices.profile.json --sink kafka:localhost:9092 --sink-opt audience=internal \
  --sink-opt registry=http://localhost:8081
```

- **The contract names a subject** (`binding.properties.registry`). The stream is serialized against that subject, in the format `binding.serialization.value` names (Avro unless it names JSON), at the version `registry.version` names. The sink never registers a schema under a subject the contract names. A subject field that no column fills, a column the subject has no field for, or a value the field's type cannot hold exactly is `FLX-3515`, found before the first record where the schema shows it. So is a schema that nests records more than 64 levels deep, or refers to a record that refers back to itself. A Protobuf subject, a Glue registry and a run with no `registry` for a stream whose contract names a subject are `FLX-3515` too.
- **No subject is named.** The schema is derived from the stream's columns and registered under the synthetic topic's `-value` subject in your registry. It is Avro by default and JSON Schema with `value-format=json`. The Avro types are those of forge's registry derivation: a DATE is `int` with `logicalType: date`, a TIMESTAMP is `long` with `timestamp-millis`, a DECIMAL is `bytes` with `logicalType: decimal`, and every field is nullable.

`registry-auth-env`, `registry-token-env` and `registry-ca-location` are in the credentials section below.

## Exactly once, and resuming

The producer is idempotent and transactional, with a `transactional.id` that is stable for the run, the stream and the topic. A retried delivery therefore fences an earlier one and aborts what it left open. An unpaced stream commits a transaction every `commit-every` seconds as it goes (20 by default: a third of `transaction-timeout`, and at most 30), each commit recording its progress as below, and once more when every row has arrived and every record has been acknowledged. A stream that takes less than that is one transaction, as it always was. A transaction may stay open for `transaction-timeout` seconds (60 by default, and at least 1, the producer's minimum). That bounds how long a producer that is killed can hold back a read-committed consumer, which waits for its transaction to be settled: the brokers abort it at their next sweep after the timeout. The producer also gives up on a record the brokers have not acknowledged within about that time, so a stall of the brokers longer than the timeout ends the stream (a delivery run again resumes it) where 15 minutes were allowed before. `commit-every` may not be more than a third of `transaction-timeout`, so a commit has the rest of the timeout to finish in. To keep an unpaced stream in one transaction, which a reader then sees whole or not at all, pass `commit-every=never`: a stream that takes longer than 90% of `transaction-timeout` is then aborted and refused with `FLX-3514`, nothing committed, so raise `transaction-timeout` together with the brokers' `transaction.max.timeout.ms` for it. A stream sent in parts that stops part-way, on an error or a refusal, leaves the parts it committed in the topic: a read-committed consumer sees them, no record in the topic says the stream is unfinished (its committed progress and the run's `sink-receipts.json`, both below, say how far it got), and a delivery run again, once what stopped it is put right, resumes after the last committed part while the brokers still hold the stream's progress.

The client sorts the errors of a transaction into three classes, and the sink acts on the class. A *retriable* error is answered by making the call again, up to three times in all. An error that *requires abort* aborts the transaction at once: none of its records is visible, and a new delivery resumes after the last commit. The same happens when the transaction fails between two calls, while records are being queued or sent; the message gives the client's reason. A *fatal* error, and any other error of the transaction's calls, as librdkafka advises, ends the producer, which is not asked to abort (it cannot): the brokers settle the transaction, and a new delivery reads the stream's committed progress and sends only what is missing. The `FLX-3505` message says which class it was. A stream that ends this way is delivered by running the same delivery again.

Each transaction also commits the stream's progress: an offset, under a consumer group named like the `transactional.id`, on partition 0 of the topic, whose value and metadata count the records sent, the order they went in and whether the stream is complete. It commits with the records or not at all. A delivery that starts reads it. A complete stream is not sent again, and a partial one resumes after its last committed record, so running the same command again after a failure sends what is missing and nothing twice.

The brokers drop that progress after `offsets.retention.minutes` (7 days by default), so the run keeps its own record in `sink-receipts.json`: the receipt of each stream delivered and, after every commit the brokers take (each part of a stream sent in parts with `commit-every` or a pace, and the last commit of any stream), a receipt of the stream so far, under `progress`, which the stream's receipt replaces when it lands. A stream that this record says reached that topic of that cluster, whole or in part, is then refused (`FLX-3514`) before anything is sent, since sending it again would duplicate what reached the topic. A topic the delivery has to create holds nothing to duplicate, so a cluster made again under the id it had (a fixed `CLUSTER_ID`, a recreated compose cluster) is delivered to. An entry is matched to the cluster by its id (`clusterId`) when the entry and the brokers both name one, so another spelling of the same brokers (`127.0.0.1:9092` for `localhost:9092`) is still refused; when either names none, it is matched by the target as written. To deliver the stream again on purpose, use another `topic-prefix`, or remove its entry from `sink-receipts.json`. This holds only where the record is: from another machine, or after the run directory was removed, a re-send after the retention duplicates. A part is recorded just after the brokers commit it, so a delivery stopped between the two leaves that last part out of the record. Two deliveries of one run can run at once, to two targets say: each locks the run directory while it rewrites the file, so neither drops the other's entries.

To deliver a run again, to the same topics, send it with the same key and value settings. The progress also records the settings that decide a record's bytes (the key columns and format, the event-time column and its default, and the value format, subject and pinned version), and a stream delivered under other ones is refused with `FLX-3504`, since its topic would hold two shapes. Deliver it to another topic with `topic-prefix` or `topic.EXPOSE`, or delete the topic and the consumer group the message names.

Read with `isolation.level=read_committed` to see each record once. Java's consumer reads `read_uncommitted` unless told otherwise, and it would see the records of an aborted attempt.

## Tell one delivery from another on the brokers

Every client of a stream names itself `flux-sink.<run id>.<slice>` (`client.id`), where the slice is the first 16 characters of the stream's output digest, the same text the `transactional.id` begins with. The brokers show that name in their request logs and metrics, and a quota on `client-id` can limit one stream. A name holds letters, digits, `.`, `_` and `-`, and at most 200 characters; one that had to be cleaned or cut ends in `-` and eight hex characters of a hash of the whole name, so two streams never share one.

The producer of an unpaced stream also reports its statistics every 10 seconds (a paced stream can sleep between two records without polling, so its producer is not asked). The sink keeps counts and times only (records, requests, bytes, retries, transmission errors, timeouts, and the 99th percentile of the round trip and of the brokers' throttle), never a broker's address or a topic. When a delivery fails after the client counted retries, errors or timeouts, the `FLX-3505` message ends with them. To see each report, set the `flux_engine.sinks.kafka` logger to `DEBUG`.

A first delivery to a newly started cluster does not fail on a group coordinator that is not there yet: the brokers build their offsets topic when the first group asks for one, and the sink waits for it, up to `timeout`, before it reads the stream's progress.

## Pace a stream

`pace=max`, the default, sends as fast as the brokers take, in the stream's order. `pace=realtime` and `pace=xN` (N a number of at least 0.001; `x2` is twice as fast as real time) hold the stream until its last row, put its records in event-time order while keeping each entity's order, and send each one when the wall clock, counted from the first record, reaches its offset from the first event time divided by N.

```text
fluxsim run . --profile ../devices.profile.json --sink kafka:localhost:9092 --sink-opt audience=internal \
  --sink-opt pace=x3600 --sink-opt commit-every=2
```

A paced stream commits a transaction at least every `commit-every` seconds (1 by default; `never` is for an unpaced stream only) and before any wait longer than that, so a read-committed consumer sees records as they are sent, and each transaction carries the progress above. A delivery resumes only in the order it began: a paced delivery and an unpaced one of the same stream do not mix (`FLX-3504`). Keys, values, timestamps and headers are the same at every pace and every `--jobs`. Pacing chooses when a record is sent and never what it holds. A paced stream is held in memory until its last row arrives (one whose keys and values pass 1 GiB is refused with `FLX-3504`, before anything is sent: use `pace=max`), and streams are delivered one after another, so pacing orders the records within a stream and not across streams.

## Performance

The figures below were measured with one delivery process on a 16-core laptop, against a local single-node Kafka 4.4 and a Karapace registry in Docker, at `pace=max`, on a bundle whose change events number about 200,000 (about 224,000 records, since each delete adds a tombstone). The machine was otherwise quiet: its load average was between 4 and 9. One Python process builds, serializes and queues every record, so the figures are that process's.

| Stream | Records per second | Values, megabytes per second | Every stream of the bundle (2.13 million records) |
|---|---|---|---|
| Change events, plain JSON | about 200,000 to 245,000 | about 54 to 66 | about 180,000 to 190,000 records per second, 11 to 12 s |
| Change events, Avro through the registry | about 97,000 to 117,000 | about 9 to 11 | about 114,000 to 124,000 records per second, 17 to 19 s |

Each figure for the events stream is the best of three deliveries on fresh topics. The two figures in a cell are two such runs of the current build, each after a run of the previous build (which gave about 195,000 and 226,000 records per second for the plain JSON events, and about 96,000 and 110,000 for the Avro events), so two runs one after the other differ by about a tenth. Planning, generating and applying that bundle took about 12 s, so a run into Kafka took about 23 s from the plan to the last commit as plain JSON and about 29 to 31 s as Avro. The figures move with what else the machine is doing, by a quarter or more on a busy laptop, so read them as an order of magnitude and measure your own from a checkout of the repository with `python -m tests.bench.kafka_real_broker --runs 3`, which starts its own broker and registry in Docker and removes them. Run it alone: it reads the records back with a `read_committed` consumer and checks the count against the sink's receipt, so a run that lost or repeated a record fails.

For each record the process finds its key and event time, builds its value (the envelope for a change event) and writes its bytes. For the plain JSON events the process spent about 0.8 to 1.1 s of processor time on 224,200 records. The bench prints how that splits, on its "processor time" line: about 0.34 s is the produce call, which it measures with a bare `confluent-kafka` producer that has the sink's own settings (transactional, a delivery callback, and delivery reports for failed records only) and sends the same records with the sink's own call, and the other 0.5 to 0.7 s builds the records. That producer sent them at about 1,140,000 records per second, so the sink reaches about a fifth of it. With a report for every record the same producer ran at about 940,000 records per second, and Kafka's own producer test sent the same values at about 690,000 to 720,000 in two runs. One Python process therefore tops out well below the client's ceiling. Plain JSON is the cheapest value format. JSON Schema first converts each value to its field's exact type (a decimal text to a decimal that fits its precision and scale, a date to its day number). Avro checks and converts each field and writes its bytes in the same pass, and it spent about 1.8 to 2.2 s of processor time on the same records, about 1 s more than plain JSON. Registering the schema and building the converters happen once, when a stream opens, and no record asks the registry for anything. A paced stream is limited by its clock, not by these figures.

Two options matter. `pace` is the one that changes the figures most: `max` sends as fast as the process can build records, and `realtime` or `xN` waits for each record's time. `compression` sets the codec of the producer's batches (`none`, `gzip`, `snappy`, `lz4` or `zstd`; `lz4` by default). On a broker on the same machine the codecs were within the noise of one another; the codec is chosen for the network and the brokers' disks, where fewer bytes are worth the cheap compression. An unpaced stream also batches for 20 ms before it sends, so the brokers get few, large requests; a paced stream keeps librdkafka's 5 ms so no record waits long past its time.

## Credentials

A credential is never an option (`FLX-3508`) and never part of the target. SASL credentials come from the environment variables that `sasl-username-env` and `sasl-password-env` name, with `security-protocol` and `sasl-mechanism` (`PLAIN`, `SCRAM-SHA-256` or `SCRAM-SHA-512`). The registry's basic credentials come from the variable `registry-auth-env` names, as `USER:PASSWORD`.

```text
export KAFKA_USER=...
export KAFKA_PASSWORD=...
fluxsim run . --profile ../devices.profile.json --sink kafka:broker-1.example.org:9093 --sink-opt audience=external \
  --sink-opt security-protocol=SASL_SSL --sink-opt sasl-mechanism=SCRAM-SHA-512 \
  --sink-opt sasl-username-env=KAFKA_USER --sink-opt sasl-password-env=KAFKA_PASSWORD \
  --sink-opt ssl-ca-location=/etc/ssl/kafka-ca.pem
```

A credential is sent only over TLS (`SASL_SSL`, an `https` registry), except a SASL credential to brokers that are all on this machine's loopback addresses. The registry's credential never goes in clear: with `registry-auth-env` every registry URL must be `https` (`FLX-3504`), because the registry client follows the environment's proxies (`HTTP_PROXY`, `ALL_PROXY`) and would send the header to a proxy in clear even for a registry on this machine. An `http` registry is for one without credentials. Over `SASL_PLAINTEXT`, which is allowed only there, use `sasl-mechanism=SCRAM-SHA-256` or `SCRAM-SHA-512`: `PLAIN` sends the password itself and is refused (`FLX-3504`). With `SASL_PLAINTEXT` the sink also reads the brokers the cluster advertises, on every client it opens (the admin client, the producer and the progress consumer), and refuses (`FLX-3504`) one that is not on this machine. A name counts as this machine only when it resolves and every address it resolves to is loopback: `localhost` is not trusted by its spelling, and `0.0.0.0` or a name that does not resolve is not loopback. Each client is given the loopback addresses the target's names resolve to when it is built, and a name that then resolves anywhere else is refused (`FLX-3504`). That settles where each client starts. The check of the advertised brokers reads the cluster's metadata when a client opens, and the client library has begun to log in to the brokers that metadata names by then, so the check stops the run and cannot stop the first exchange with a broker it refuses. It does not look again at brokers the cluster names later, or at a name that answers differently later. Over `SASL_PLAINTEXT` that exchange is SCRAM, which does not carry the password. Use `SASL_SSL` for a cluster you do not run yourself. `registry` may list several URLs separated by commas, each checked the same way (with `registry-auth-env`, all `https`). `ssl-ca-location` and `registry-ca-location` name certificate files. A missing variable is `FLX-3504`, naming the variable and never a value, and an error a library raises is scrubbed of every credential before it is shown. librdkafka's log goes to the `flux_engine.sinks.kafka` logger, never straight to the terminal, and each line is scrubbed of the credentials like an error.

### Log in with a token from an identity provider

For brokers that accept OAuth 2.0 tokens (SASL/OAUTHBEARER), set `sasl-mechanism=OAUTHBEARER` and name the issuer's token endpoint and the variables that hold the client's id and secret. The client library asks the endpoint for a token with the client credentials grant, keeps it, and asks again before it expires. The sink never reads, stores or logs the token.

```text
export OAUTH_CLIENT_ID=...
export OAUTH_CLIENT_SECRET=...
fluxsim run . --profile ../devices.profile.json --sink kafka:broker-1.example.org:9093 --sink-opt audience=external \
  --sink-opt sasl-mechanism=OAUTHBEARER \
  --sink-opt oauth-client-id-env=OAUTH_CLIENT_ID --sink-opt oauth-client-secret-env=OAUTH_CLIENT_SECRET \
  --sink-opt oauth-endpoint=https://login.example.org/oauth2/token --sink-opt oauth-scope=kafka.write \
  --sink-opt ssl-ca-location=/etc/ssl/kafka-ca.pem
```

`oauth-endpoint` is an `https` URL with no user information, query or fragment. `oauth-scope` is optional: scope names of letters, digits and `.` `_` `:` `/` `-`, separated by single spaces (the client library puts the scope into the token request as it is given, so a character that a form gives a meaning is refused). `oauth-ca-location` names the file, or the directory, of authorities that signed the issuer's certificate; without it the system's are used, and the check of the issuer's certificate and of the brokers' stays on. The protocol is `SASL_SSL`, and nothing else is accepted, on this machine too: anyone who sees a bearer token can replay it, so the exception that lets a password go to this machine without TLS does not apply (`FLX-3504`). The options of a user and a password (`sasl-username-env`, `sasl-password-env`) are not given with it. When the issuer refuses the client's id and secret, or the brokers refuse its token, the run stops at the first request to the brokers with a transport failure from the client library. The error adds the library's own line about the login when it logs one, such as the HTTP status, and the reason is in the issuer's own log.

### Present a client certificate

For brokers that ask for a client certificate (mutual TLS), name the certificate and its private key as PEM files. When the key is encrypted, `mtls-key-password-env` names the variable that holds its passphrase. Without a SASL option the protocol is `SSL`, and with one `SASL_SSL`; the certificate goes with a password login or a token, or alone.

```text
export KAFKA_KEY_PASSPHRASE=...
fluxsim run . --profile ../devices.profile.json --sink kafka:broker-1.example.org:9093 --sink-opt audience=external \
  --sink-opt ssl-ca-location=/etc/ssl/kafka-ca.pem \
  --sink-opt mtls-certificate-location=/etc/ssl/flux-client.pem \
  --sink-opt mtls-key-location=/etc/ssl/flux-client-key.pem \
  --sink-opt mtls-key-password-env=KAFKA_KEY_PASSPHRASE
```

The two files are given together. They are looked at when a stream starts, and one that is missing or unreadable is `FLX-3504` that names its option and never its path. The key is opened there too: an encrypted key with no passphrase, a wrong passphrase, or a file that is no PEM private key is `FLX-3504` that names the option, never the passphrase. Keep the key readable by the account that runs the sink alone.

### Give the registry a token or a certificate

`registry-token-env` names a variable that holds a bearer token, which the registry client sends as `Authorization: Bearer TOKEN` with every request. A token is one run of letters, digits and `-` `.` `_` `~` `+` `/`, with `=` at the end (a JWT or an opaque token), so a space or a line break in it is refused (`FLX-3504`, naming the variable). Every registry URL must be `https`, as for `registry-auth-env`, and the two are not given together. `registry-certificate-location`, `registry-key-location` and `registry-key-password-env` give the registry client a certificate, as the `mtls-*` options do for the brokers, and need an `https` registry as well. The sink does not fetch a token for the registry: refresh the variable between runs. With a proxy set in the environment (`HTTPS_PROXY`, `ALL_PROXY`), the token endpoint and the registry are reached through it: TLS stays end to end, but the proxy sees the host names.

## The options

| Option | Meaning |
|---|---|
| `audience` | `internal` or `external`; required |
| `registry`, `registry-auth-env`, `registry-ca-location` | the registry, and where its credentials and certificates come from |
| `topic-prefix`, `topic.EXPOSE` | the topic's prefix and a stream's name |
| `key.EXPOSE`, `key-format` | the key columns, and `string` or `json` |
| `timestamp.EXPOSE` | the timestamp column |
| `compact.EXPOSE` | `true` to write a table keyed by its whole primary entity to a compacted topic; not for an event history, nor for a table whose rows come from the scenario |
| `lineage-headers` | `true` to add the run's lineage job and dataset to each record's headers; internal audience only |
| `value-format` | `json` for a derived JSON Schema instead of Avro |
| `pace`, `commit-every` | `max`, `realtime` or `xN` (N at least 0.001); and the seconds between transactions (at least 0.1; 1 by default for a paced stream, and for an unpaced one a third of `transaction-timeout`, at most 30 (20 at the default); `never` keeps an unpaced stream in one transaction) |
| `transaction-timeout` | the seconds a transaction may stay open, 60 by default; at least 1 (the producer's 1000 ms), at most the brokers' `transaction.max.timeout.ms`, and at most 2147483 |
| `compression` | `none`, `gzip`, `snappy`, `lz4` (the default) or `zstd`: the codec of the producer's batches |
| `partitions`, `replication-factor` | for a topic the sink creates; at most 2147483647 and 32767; on a cluster of three brokers or more, `replication-factor` is 3 unless given, and at least 3 |
| `retention` | how long a topic the sink creates keeps a record: `forever` (the default, `retention.ms=-1`) or a number of seconds, at least 7200; a compacted topic keeps `retention.ms=-1`, and the log and the receipt say so |
| `timeout` | the time limit for a broker or registry call, in seconds; at most 3600 |
| `security-protocol`, `sasl-mechanism`, `sasl-username-env`, `sasl-password-env`, `ssl-ca-location` | the connection |
| `oauth-client-id-env`, `oauth-client-secret-env`, `oauth-endpoint`, `oauth-scope`, `oauth-ca-location` | the login of `sasl-mechanism=OAUTHBEARER`: the client's credentials, the issuer's endpoint and its authorities |
| `mtls-certificate-location`, `mtls-key-location`, `mtls-key-password-env` | the client certificate of mutual TLS to the brokers |
| `registry-token-env`, `registry-certificate-location`, `registry-key-location`, `registry-key-password-env` | the registry's bearer token and client certificate |

Any other option is `FLX-3504`, as for every sink.

## Read the receipt

Every record carries headers that label it synthetic and name its stream: `flux.synthetic` (`true`), `flux.run-id`, `flux.expose`, `flux.output-digest` and `flux.row`, the row's position in the stream.

With `lineage-headers=true`, each record also carries, before `flux.row`, the names the run's own OpenLineage event gives: `flux.lineage.job-namespace` (`flux://` and the Simulation's id), `flux.lineage.job-name` (the Simulation's id), and `flux.lineage.dataset-namespace` and `flux.lineage.dataset-name`, the expose's dataset. The dataset is named as the lineage event names it, without any credential the binding's location holds, and a value that still holds one is left out. It names the contract's real binding, so the option is refused for `audience=external`. A receipt then says `lineageHeaders`, and the receipt of a stream written with `compact.EXPOSE` says its `cleanupPolicy`.

The run's `sink-receipts.json` holds one receipt for each stream. It names the topic and its partition count, the shape (`debezium` or `row`), the value format and subject, the key format, the pace, the compression, the transactions, the records sent and the records skipped as already delivered, the audience, and the grade. The grade is the run's, or, when `--profile` was given, the weaker of the run's and the one worked out from the profile, which is also recorded as `profileGrade`. `gradeSource` says which the grade was held to: `profile`, or `plan` when the grade is the run's own record alone. A stream that stopped after committing part of itself has an entry under `progress` instead, a receipt of the stream so far that counts the records `committed`. The file holds no credential.

The streams are also in the run directory as NDJSON, as for every sink, and those files are what the `outputDigest` covers. The shapes the sink reads are in [ADR 0027](../adr/0027-a-history-projects-snapshots-events-and-periods.md), and the grades it gates on are in [ADR 0020](../adr/0020-privacy-grades.md).

## Stream a living clone

`fluxsim clone up` and `fluxsim clone resume` take `--to kafka:HOST:PORT` and the same settings as `--sink-opt`, given as `--to-opt`. The audience gate above applies unchanged: a clone of a bundle whose Simulation pins no profile, the built-in demo world included, has no privacy grade and is refused with `FLX-3512`. Each tick is one transaction that holds the tick's records and the clone's progress on a compacted topic of its own, so a resume sends only the ticks Kafka lacks. A clone's topics are named `flux-clone-<clone id>.<stream>`, not `sim.<stream>` as `fluxsim run --sink kafka:` names them. The records of a clone do not name the clone, and their row numbers start again at 0 with each clone, so two clones of one bundle, or a clone and a run's delivery, would write into one topic and interleave. Each clone has a topic of its own instead. `--to-opt topic-prefix=PREFIX` gives the topics another name, and then the same prefix for two clones is your choice.

The progress topic is an input the clone trusts to say how far it got. A record that is not the clone's, was made with other settings or does not match the clone's leaves is refused, but a genuine older record written again is true of the clone at its tick, and the clone would send the ticks after it a second time. Grant Write on the progress topic and on the clone's data topics to the clone's principal only, and read the data topics with `isolation.level=read_committed`.

### Try a clone's Kafka target on this machine

`fluxsim clone up --local` starts a Kafka broker in Docker for the run and removes it afterwards, so you can try a clone's Kafka target without running a cluster. It takes the place of `--to`, and `--to-opt` still gives the settings:

<!-- skip: next "needs Docker and a bundle that pins a profile, which this page does not build; tests/clone/test_local_broker_live.py runs it against a real container" -->

```bash
fluxsim clone up ./bundle --profile profile.yaml --ticks 30 --local --to-opt audience=internal
```

It first checks that Docker answers, then shows the commands it will run and asks before it runs them. `--yes` agrees without asking, and with no terminal and no `--yes` nothing starts. When the broker is up, its address is printed on standard error, and it lives as long as the run: give a `--pace` such as `x3600` and no `--ticks` to keep it up while you read the topics with a Kafka client, and stop the clone with Ctrl-C or `fluxsim clone stop`. One port is published, on `127.0.0.1`, and Docker picks the host port. The broker runs on a network made for the run, which no other container is on and which is removed with it, so its controller and inter-broker listeners cannot be reached from other networks. The broker takes plaintext with no login, and Docker lets a container on another network connect to the published port by the broker's container address: do not send it rows you would not show such a container. The image is pinned by digest, nothing is mounted, and if it is not on the machine the pull is one of the commands shown. Settings for a login, TLS, a registry or more than one replica are refused, since the broker is one plaintext node. It needs Docker on a local unix socket, so Linux or macOS.

The audience gate applies as it does for `--to kafka:`: the built-in demo world, and any bundle whose Simulation pins no profile, is refused with `FLX-3512` before any container starts, so use a bundle that pins a profile and give `--profile FILE`. A clone cannot be resumed against the local broker, since it is gone; resume it with `--to kafka:HOST:PORT` on a broker of your own, which is sent the clone's ticks from the first. If the process is killed outright, the container can be left running: remove it with `docker rm -f -v ID` (find it with `docker ps --filter label=flux.local-broker`).

## Read next

- [Runs offline: your data and your model stay yours](../explanation/offline.md): every place the network can be touched, and how to keep it off.
- [Load a simulation into a database](./load-a-simulation-into-a-database.md): write rows to files, a database or an object store.
