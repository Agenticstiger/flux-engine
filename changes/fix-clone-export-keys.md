### Fixed

- `fluxsim clone export` gives each version the clone added a surrogate key of its own. It repeated the key of the
  entity's version before, so an exported history held several rows under one primary key. A version now takes the key
  of its place among the rows the history gains, by start, entity and version, and keeps it in every later export. A
  fork's export has the same keys until the fork takes an entry of its own. An export whose added versions run past the
  room of a short STRING key is refused with `FLX-3403`. Make an existing export again, into a new folder: a new one has
  other keys on those versions, so other bytes and another run digest, under the run id it had. A history keyed by its
  entity and start is not affected.
