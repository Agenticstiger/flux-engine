### Fixed

- A rule that sets a column a history sets itself is refused by `validate` and `plan`
  (`FLX-6210`): its natural entity, the start or the end of its validity window, or its
  `activation` column. Such a rule wrote over the history with no message, so two entities
  could share a key and a version could end before it started. This holds for every form:
  a `dependency` into the column, a contract or FLUX-side `derive` of it, a check with
  `generates` on it, and a `sharedColumns` or `sharedAttribute` copy the run makes into it.
  0.19.0 ran most of them. A copy into the entity is not made, as before, since it is a key.
  Write the rule so that the entity or the date determines the other columns, or leave
  the column out of it, since the history sets it. A check that only states something about
  these columns is counted as before, and a recorded plan that holds such a rule still replays.
- `init` writes no history for an expose whose contract holds such a rule, and its report says
  why; with the rule on the activation column it writes the history without that member. It no
  longer names a history's own column in a check's `generates` from a statistic over joined rows.
