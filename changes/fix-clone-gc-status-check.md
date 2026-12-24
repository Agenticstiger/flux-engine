### Fixed

- `fluxsim clone gc` no longer keeps an expired fork as `running: a writer holds its lock` when a status check, such as the
  one the terminal view makes every second, looks at the fork at that instant. It waits such a check out, for up to a second. A
  clone that does run is still kept, and told at once, so a sweep over many running clones takes no longer.
