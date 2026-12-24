### Changed

- `fluxsim verify` exits 1 when the checks of one table could not be made: a rule this version of the engine refuses,
  rows it cannot read, or a table the Simulation emits and the run lacks. When nothing else fails, the code is the
  refusal's own, or `FLX-8001` for rows. Every other table is still checked and reported. `verify` used to exit 0 with the line
  `checks: not run`, and `--update-golden` recorded a baseline. `fluxsim ship`, which packed such a run without saying
  so, now packs nothing, exits 1 and names the table as withheld. A check left out by design, such as one that reads a
  hidden table or a hidden column, still fails nothing, and for a run it packs `ship` now prints its `checks: not run`
  line as `verify` does.
  The date facts of a table whose rules read a hidden column are now scored; they were left out with the rules.
  **Upgrading:** a pipeline that verifies or ships runs an earlier version recorded can turn red. Verify such a run with
  the version that recorded it, or correct the bundle and plan again.
