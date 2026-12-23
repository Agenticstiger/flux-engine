### Added

- `fluxsim boundary count` takes `--max-log-bytes N`, the most bytes of the event log it reads. The limit was 16 MiB with no way to raise it, and it still is 16 MiB when the option is not given. The refusal of a larger log (`FLX-5043`), the help and the reference page name the limit and the option. The reader's other bounds, such as 2,000,000 opening brackets in one file, stay as they are, and the reference page lists them.
