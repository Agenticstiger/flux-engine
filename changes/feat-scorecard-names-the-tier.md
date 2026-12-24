### Added

- The scorecard of a run that pins a coarse or distorted profile says so: format `1-8-0` adds the `confidentiality`
  member, with the profile's tier and, for each scaled column, the widest distortion band the profile states for it
  (`under2`, `2to5` or `5andOver`). `fluxsim ship` packs the scorecard, so whoever is given the evidence pack can read
  how far the figures behind the run were moved. The scores do not change.
  **Upgrading:** the bytes of `scorecard.json` change only for a coarse or distorted run that is verified or shipped
  again. Every other scorecard keeps its format number and its bytes.
