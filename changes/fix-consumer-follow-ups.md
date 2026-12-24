### Changed

- `--sink-opt` of `fluxsim run` and `fluxsim apply`, and `--to-opt` of `fluxsim clone up` and `fluxsim clone resume`,
  take each key once. A key given twice is a usage error (exit status 2) that says which two options repeat it. It names
  the key when it is shaped like an option's, and never prints a value. The last value used to win without a word.
  **Upgrading:** a command line that gives one key twice stops now. Keep the value you mean.
- Importing `flux_engine.engine` no longer imports `verify` and `ship`; their first call does. The import takes about a
  tenth of a second less.

### Fixed

- The refusals `FLX-2118` and `FLX-8003` quote a directory whose name is not plain text, such as one with a line break,
  so the message stays on one line.
