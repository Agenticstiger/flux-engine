### Changed

- The Kafka sink writes Avro values faster. A writer built once for each schema now turns a rendered row into
  Avro bytes in one pass, with the same checks and the same refusals as before, and the same bytes fastavro writes.
  A schema with a type, a logical type or a default the writer does not cover is written as before. On the change
  events of the devices bundle the step that serializes a record fell from about 20 to about 5.5 microseconds, and
  on plain rows from about 10.5 to about 3.9.

### Fixed

- A registry subject whose schema nests records more than 64 levels deep, or refers to a record that refers back to
  itself, is refused with `FLX-3515` naming the field. It used to end in a recursion error.
