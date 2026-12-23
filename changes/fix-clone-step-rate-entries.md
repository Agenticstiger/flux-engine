### Fixed

- An entry on a clone's `dwell.rate` is refused when it could take an entity past 4,096 steps in one tick. Such an entry was
  accepted when it was inside `times`, and the clone then stopped with `FLX-3406` at a tick no `fluxsim clone resume` got past.
  The refusal names the largest multiplier the group can take, and it holds for a person's entry and for a model's. It
  counts the whole days a tick reads when records are dates, the longest lag of the events, every step before the first
  record, and the steps an entity can take in other levels. No group can be sped up where
  the shortest dwell of any level alone gives more than 3,615 expected steps over the tick and the longest lag: with a daily
  tick and lags of up to 7 days that is a dwell under 3.2 minutes.
- A clone that is already stopped this way can go on, and the message of that `FLX-3406` says how. Give each group the entry
  sped up a lower multiplier with `fluxsim clone entry add` (1000 is the bundle's own rate): it takes effect from the tick
  that was refused. If a lag held back steps drawn before that tick and it is still refused, fork the clone at the tick before
  the fast entry's with `fluxsim clone fork --at` and go on from the fork, or start the clone again when that entry is of tick 1.

### Known issues

- A bundle whose own dwell is short can still stop a clone at a tick with `FLX-3406`. The check at the start of a clone compares
  the expected number of steps in one tick with the cap. It leaves no room for chance, and it does not count a lag, or the
  days before the first record when the records are dates and the tick is under a day. In such a bundle two
  other entries, which are not held to the cap, can also bring a clone to it: one on a transition row, which can send entities to
  the short dwell more often, and one that lowers `end.hazardPerYear`, under which entities go on that would have ended.
