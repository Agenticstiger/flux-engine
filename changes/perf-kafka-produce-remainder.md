### Changed

- The Kafka sink queues a stream's records with less work for each record. It hands its producer a chunk of records
  at a time, and the producer calls the client with positional arguments, which the client parses faster than
  keywords. A delivery that fails still stops the stream and the commit at the same record, the client is still
  polled after every 1,000th record, and no record's key, value, timestamp, headers or partition changes. On
  librdkafka's mock cluster the whole sink used 12 to 18% less processor time for each record; against a real broker
  the plain JSON change events of the devices bundle ran 3 to 9% faster in two runs, which is within the spread
  between runs. The Kafka how-to guide has the current figures.
