### Changed

- The Kafka sink's transactions are shorter and its errors are acted on by class. `transaction-timeout` is now 60
  seconds, not 900, so a producer that is killed holds back a read-committed consumer for at most that, plus the
  brokers' sweep, where it held it back for up to 15 minutes. An unpaced stream now commits every `commit-every`
  seconds as it goes, by default a third of `transaction-timeout` and at most 30 (20 at the default timeout), each
  commit recording the stream's progress, so resume and exactly once hold; a stream that finishes sooner is one
  transaction, as before. `commit-every=never` keeps an unpaced stream in one transaction, which is refused at 90% of
  `transaction-timeout`, as before, when it does not fit. A stream that runs past the interval is now visible in parts
  while it is sent, and a refusal part-way leaves the parts committed, which a resume skips. The errors of a
  transaction are sorted as the client sorts them: a retriable error is answered by calling again (three calls in
  all), an error that requires abort aborts the transaction at once, and a fatal error ends the producer, which is not
  asked to abort. The `FLX-3505` message says which class it was and what a new delivery does. No record's bytes, keys
  or timestamps change, and no digest moves.

  Upgrading: a consumer that reads with `isolation.level=read_committed` used to see an unpaced stream whole or not at
  all, and now sees it in parts, each part visible once it is committed, when the stream takes longer than the
  interval. An explicit `commit-every` above a third of `transaction-timeout` (20 seconds at the new default) is now
  refused with `FLX-3504`, as one above a third of 900 seconds was before: raise `transaction-timeout` with it. To get
  the old behaviour back, pass `--sink-opt commit-every=never` (and raise `transaction-timeout`,
  with the brokers' `transaction.max.timeout.ms`, for a stream that needs longer than 54 seconds). A delivery that
  stops part-way and is run again resumes from the last committed part, not from the start: the records of that part
  are not sent again, and the rest are. A topic written before this holds one whole stream, which a resume skips. A delivery that stopped after its first part can be run again only unpaced, as it began: with a `pace` it is refused with `FLX-3504`. The producer also gives up on a record the brokers have not acknowledged within about the transaction timeout, so a stall of the brokers longer than 60 seconds now ends the stream, which a new delivery resumes.
