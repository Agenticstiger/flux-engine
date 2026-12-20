### Added

- `fluxsim clone try` and `fluxsim clone up` take `--scale F`, which sizes the genesis run as `fluxsim run --scale` does:
  every emit's rows and the span of every integer or decimal key column move together, so `clone up --scale 100 --ticks 30` makes
  the demo world's 1,000 members 100,000 and runs 30 daily ticks of it. The facade callables `clone_try` and `clone_up` take
  `scale`, and so do the server tools `clone_try`, `clone_up_prepare` and `clone_up_complete`; the prepared plan names the
  size and the rows its emits declare, its token is bound to both, and a start that declares more than a million rows is
  refused, so a client of the server cannot start a clone of any size. The result of a sized `clone up` names its `scale`. A try still refuses a genesis of more than a million rows and now says the size it
  was asked for and that `clone up` has no such ceiling. `clone start` takes a recorded run, which records its size, so it
  refuses `--scale` and says so.
