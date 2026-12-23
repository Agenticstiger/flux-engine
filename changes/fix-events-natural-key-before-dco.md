### Fixed

- An `events` entry that maps the event's own key column, the one that holds the history's
  natural entity, under `before` while `on` keeps `c`, or under `after` while it keeps `d`, is
  refused by `validate` and for a new plan with `FLX-3403`. The key was NULL on every such event,
  so `--verify` refused the run and no sink received a row, while `validate` accepted the bundle
  (#164). An entry under `after` in a history where no entity ends emptied nothing, so its runs
  passed, and it is refused too. The message says what to change. A run or a clone that was made
  with such an entry is read as it was made: `verify` still fails the run whose events lost their
  key, and `replay` and `apply --run-id` still make it again. Another column that reads the
  natural entity, such as `before: {previous_account_id: account_id}`, is read as before.
