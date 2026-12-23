### Fixed

- A snapshot sent to Kafka with a `--sink-opt key.EXPOSE` that leaves out a column of its
  history's entity is refused (`FLX-3504`) before anything is sent, and the message names the
  key to use. A snapshot's topic is compacted, so with a column whose values repeat only one
  record of each value was kept, with no message.
