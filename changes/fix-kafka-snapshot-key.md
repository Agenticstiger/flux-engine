### Fixed

- A snapshot sent to Kafka with a `--sink-opt key.EXPOSE` that leaves out a column of its
  history's entity is refused (`FLX-3504`) before anything is sent, and the message names the
  key to use. A snapshot's topic is compacted, so with a column whose values repeat only one
  record of each value was kept, with no message. A delivery that 0.19.0 sent, whole or in
  part, with a key that is refused now cannot be taken up again: with the old key it is refused,
  and with another key, while the brokers keep its progress, the sink finds a delivery made with
  other key settings. Deliver it to another topic (`topic-prefix` or `topic.EXPOSE`), or delete the topic and its
  consumer group.
