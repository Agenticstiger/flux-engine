### Changed

- `fluxsim verify` exits 1 when it cannot read what the run's own bundle declares, with the code of the refusal, as
  `fluxsim ship` does. This happens when the bundle is the one the run was made from and holds an entry this version of
  the engine refuses. `verify` used to exit 0 with the line `checks: not run`, although it had checked none of the
  rules, relationships and ranges, and `--update-golden` recorded a baseline. The other legs still run and are reported;
  a bundle that declares `consumers` is refused before them, as it was. A note that the checks of a single table were not
  run still does not fail the run.
  **Upgrading:** a pipeline that verifies runs an earlier version recorded can turn red. Verify such a run with the
  version that recorded it, which the message names, or correct the bundle and plan again.
