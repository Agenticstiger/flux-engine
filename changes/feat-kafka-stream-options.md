### Added

- `fluxsim run --sink kafka:` takes `--sink-opt compact.EXPOSE=true`: a table keyed by its
  whole primary entity is written to a compacted topic, which a topic the sink creates gets
  without a retention limit. It is refused for an event history and for a table keyed by other
  columns, whose repeated keys compaction would shorten.
- `--sink-opt lineage-headers=true` adds the run's lineage job and the expose's dataset to each
  Kafka record's headers, as the run's OpenLineage event names them and without any credential.
  It is refused for an external audience.
- A stream of 1,000,000 rows or more sent to a Kafka topic of one partition is logged as a
  warning that names the topic and the `partitions` option. Nothing it writes changes.

### Changed

- `--sink-opt retention` applies to the Kafka topics that delete. A snapshot's compacted topic
  is created with `retention.ms=-1` instead of the option's value, which a topic that only
  compacts ignored. A warning names each compacted topic the option was not applied to, and
  each receipt records the retention under `retention` when the option is given.

### Fixed

- A stream that compaction would shorten is refused before anything is sent when its existing
  Kafka topic compacts: an event history (`history`, `events` or `periods`), whose earlier
  events compaction deleted, and a table not keyed by its whole primary entity, whose repeated
  keys kept only their last row. A living clone's topics are checked the same way.
