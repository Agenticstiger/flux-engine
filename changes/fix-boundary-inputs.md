### Fixed

- Text is put in Unicode normal form C by one function, in time that grows with its length. The
  result is the same text, so no digest moves and nothing more is refused.
- `fluxsim verify`, `fluxsim ship` and `fluxsim run` refuse a `--trust-owner-key` of small order
  (`FLX-5046`): such a key identifies no owner.
