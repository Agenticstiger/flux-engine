### Fixed

- `fluxsim ship` refuses a run whose files are more than an evidence archive may hold: 256 MiB before compression, or
  10,000 files. It exits 1, writes no pack, and says which limit was passed; past 256 MiB it names the largest files. It
  printed `shipped` and exited 0 before, and `flux_engine.evidence.pack.verify_evidence`, as well as `flux-spec`'s own
  check, then refused the archive it had written.
