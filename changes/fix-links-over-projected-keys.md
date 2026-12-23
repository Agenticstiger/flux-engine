### Fixed

- `fluxsim plan` refuses a rule of another table that reads on through a snapshot or a table of change events, over a link
  whose key the projection sets (`FLX-3403`). An audit that read `change.subscription.status` got the value of another
  subscription than the event names, on nearly every row, and `fluxsim verify` failed the run. The refusal names the rule,
  the path and the key, and says what to read instead: the projected table holds its version's values under the
  history's own names. A column of the projected table drawn `given` a column over such a link, or a foreign key it
  copies through one, is refused too. The first followed another row's level, and `verify` did not see it. A bundle that declares such a link and reads nothing through it plans as before, and a
  recorded plan replays as it was made (ADR 0027).
