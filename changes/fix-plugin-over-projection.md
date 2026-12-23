### Fixed

- `fluxsim plan` and `fluxsim validate` refuse a generator plugin on a table made from a history by a `snapshots`, `events` or
  `periods` entry (`FLX-3105`, naming the history and the columns). The rows of such a table follow from the history. On a
  snapshot the plugin's values were never used, while the plan recorded the plugin for the table; an `events` or `periods`
  table with any row passed `validate` and stopped `plan` with `FLX-3402`. Leave the plugin off such a table. A plan recorded
  earlier still applies and replays as it was made.
