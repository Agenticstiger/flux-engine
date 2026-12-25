### Added

- A sink of your own can read a stream's rows once before it is given the first one: `StreamContext.read_again`. It is
  `None` where the rows cannot be read a second time.

### Fixed

- A stream that the time limits of a Kafka topic (`retention.ms`, `message.timestamp.before.max.ms`, `after.max.ms`)
  would refuse for one of its records is refused before its first record is sent (`FLX-3514`). The record could come late
  in the stream, or late at a pace slower than real time, and the parts committed before it stayed on the topic. The
  message now says that nothing of the stream was sent, or how many of its records the topic holds from an earlier
  delivery.
