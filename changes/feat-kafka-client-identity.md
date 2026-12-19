### Added

- The Kafka sink's clients carry a name, `flux-sink.<run id>.<slice>`, as their `client.id`, so a broker's logs, request
  metrics and `client-id` quotas tell one stream of a delivery from another. The producer of an unpaced stream
  reports its statistics every 10 seconds, and the sink keeps the counts and times of the last report (records, requests, retries, errors,
  timeouts, and the 99th percentile of the round trip and the throttle) and never a broker's address or a topic. A
  failure that follows retries, errors or timeouts says how many the client counted. Nothing in a record, a key or a
  digest changes.

### Fixed

- The first delivery to a Kafka cluster that has just started no longer fails with `FLX-3505` and `NOT_COORDINATOR`.
  The brokers build their offsets topic when the first group asks for it, and until a coordinator is elected the read
  of a stream's progress is answered `COORDINATOR_LOAD_IN_PROGRESS`, `COORDINATOR_NOT_AVAILABLE` or `NOT_COORDINATOR`.
  The sink now waits for it, up to `timeout`, as it already waited out a topic whose leader was not yet elected.
