### Added

- `fluxsim clone up` and `fluxsim clone resume` take `--to kafka:HOST:PORT`, with `--to-opt KEY=VALUE` for its
  settings. Each tick goes to the clone's topics, one topic a stream named from the clone's id unless `topic-prefix` says another, as one transaction that also holds the clone's
  progress on a compacted topic of its own, once the tick is committed in the clone directory. A resume fences an earlier
  writer, reads the progress, refuses a record that is another clone's, was made with other settings or does not match the
  clone's leaves, and sends only the ticks Kafka lacks. The audience gate is the Kafka sink's: a clone of a bundle whose
  Simulation pins no profile, the built-in demo world included, is refused with `FLX-3512` before a topic is made.
  A topic the clone makes keeps every record, and an existing topic whose retention would delete the stream is refused
  before anything is sent. Values are plain JSON; a registry is not built for a clone yet.
