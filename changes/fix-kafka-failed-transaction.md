### Fixed

- The Kafka sink says why a delivery stopped when its transaction failed while records were being queued or sent, and
  that a new delivery resumes after the last commit. The message was only `Erroneous state`, or that a record was
  dropped (`FLX-3505`), and the reason stood in the log alone. A living clone's Kafka target sends its records the same
  way and says the same.
- A Kafka delivery that cannot reach the brokers tries to abort its transaction for one `timeout` in all. It could take
  one more when the stream was closed.
