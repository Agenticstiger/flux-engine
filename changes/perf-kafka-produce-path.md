### Changed

- The Kafka sink spends less CPU on each record it sends. The producer now asks the client for a delivery report only
  when a record fails, so an acknowledged record no longer runs a callback in Python, and the call that queues a record
  is bound once for a delivery instead of once per record. A mixed batch of operations also gathers its tokens for
  each operation in one call. A record that fails still stops the commit, and a delivery's receipt still counts only
  what a `read_committed` reader finds on the topic. No record's bytes, keys or timestamps change, and no digest
  moves. Against a single-node broker, a delivery of plain JSON change events ran about 10% faster in records per
  second and used 8 to 14% less CPU; the Kafka how-to guide has the current figures.
