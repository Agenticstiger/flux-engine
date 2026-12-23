### Fixed

- Two more entries are refused when they could take an entity of a clone past 4,096 steps in one tick: a row of `transitions`,
  which can send an entity to a short dwell more often, and a value below 1000 on `end.hazardPerYear`, under which an entity goes
  on that would have ended. Such an entry was accepted, and the clone could then stop with `FLX-3406` at a tick no
  `fluxsim clone resume` got past. Both are refused only where an entity that stayed in the shortest dwell would be expected to take more than
  3,615 steps in what one tick can read, the longest lag among it: with a daily tick and lags of up to 7 days that is a dwell
  under 3.2 minutes. A rate that an earlier version took and this one refuses counts as such a dwell. The bundle's own row, and a value of 1000 or more, are always taken, and so is a row of a column that
  no dwell, no hazard and no other open parameter reads.
- A clone that such an entry has already stopped can go on, and the message of that `FLX-3406` says how: give each group the
  bundle's own row, or 1000, with `fluxsim clone entry add`, or fork the clone at the tick before the entry's.

### Known issues

- In a row of more than about 2,000 states, most of them with a share under one millionth, the bundle's own row may be impossible to
  give in whole millionths, so `fluxsim clone entry add` refuses every row there. A row that does pass can still stop the clone.
