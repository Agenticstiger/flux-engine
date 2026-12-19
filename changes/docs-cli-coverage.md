### Added

- Every `fluxsim` command is now held to the documentation. A command has to be run by a `console` or `bash`
  block of a page that the documentation tests run, or be listed in `tests/docs/cli_coverage.py` with the
  reason no page runs it yet, and the list may only get shorter: 31 of the 48 commands are on it today, among
  them the `clone`, `models` and `offline-kit` commands. A pull request that adds a command adds a block that
  runs it, or a list entry with the reason. `make docs-check` runs the check, `python -m
  tests.docs.cli_coverage --list` shows where each command runs, and `tests/docs/test_cli_coverage.py` holds it
  on every pull request.
