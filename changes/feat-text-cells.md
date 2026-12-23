### Added

- A string column can hold plausible text from a pinned Faker. List the column under the new `text`
  key of a Simulation, with one of 25 formatters (`name`, `street_address`, `sentence` and others)
  and an exact share for each locale. Each value depends on its row alone, so any `--jobs` or
  `--shard` writes the same bytes, on every Python version. A history repeats an entity's text on
  its versions, and a clone goes on writing it. A bundle without the key keeps every byte. Kernel
  0.2.0 only (ADR 0030, KERNEL-SPEC-2 section 6.5).
- The `[text]` extra installs `faker==40.54.0`. A run of a bundle with text cells under another
  Faker, or under none, is refused with `FLX-3423`.
- `FLX-3424` refuses a text value that does not fit its column, and names the row.
