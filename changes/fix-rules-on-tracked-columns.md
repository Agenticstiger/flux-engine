### Fixed

- A rule that sets a tracked column of a history is refused by `validate` and `plan`
  (`FLX-6210`), as ADR 0017 and the how-to on histories already said. A `dependency` or a
  `derive` onto such a column wrote over the drawn changes with no message, so a change between
  two versions could change nothing. Stop tracking the column, or let the rule read it and set
  another. A recorded plan that holds such a rule still replays.
- `init` no longer tracks a column that a `derive` with a `when` or an `aggregate` sets: it
  carries the column, and its report says so.
- `init` no longer writes `generates` onto a column that a history of the bundle tracks or ends on.
  A statistic over joined rows could ask for it, and the rule wrote over the drawn changes. The
  statistic is now unused, with the reason.
