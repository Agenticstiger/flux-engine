### Fixed

- `fluxsim verify` counts one more fault of a history: under `closeLast`, an entity whose last version carries the
  `end.value` and is still open. The end value and a closed end say the same there, and `history:one_current` checked one
  direction only: a version closed without the value failed, and one left open with it passed on every line. The engine
  always writes both, so a right run passes as before. Rows changed after `apply` are refused by the run's digest, as
  before, so no run is known that this line fails now.
