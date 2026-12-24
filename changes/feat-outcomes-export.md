### Added

- `export_outcomes` and `import_outcomes` in the unpublished `flux-engine-agentic` distribution move
  the recorded outcomes of a model-assisted clone to another machine in a folder, where the clone is
  replayed to the same head with no model and no network. An import needs the head from the caller,
  refuses an outcome or an entry that is not the one the leaves bind, naming its tick, and
  is for a replay only. The result says what the folder holds that may be private.
  `docs/spec/OUTCOMES-FOLDER-SPEC.md` has the format and what an import cannot prove.
- `FLX-4124` (a folder of a clone's outcomes cannot be written, or does not hold what it says).
