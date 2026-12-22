### Fixed

- An `events` entry that maps the event's own key column, the one that holds the history's
  natural entity, under `before` while `on` keeps `c`, or under `after` while it keeps `d`, is
  refused with `FLX-3403`. The key was NULL on every such event, so `--verify` refused every run
  and no sink received a row, while `validate` accepted the bundle (#164). The message says what
  to change. Another column that reads the natural entity, such as
  `before: {previous_account_id: account_id}`, is read as before.
