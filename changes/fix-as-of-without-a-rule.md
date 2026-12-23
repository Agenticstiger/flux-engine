### Fixed

- A run follows the `asOf` entry of a table that has no rule of its own. Where another table read through that link, such
  as a payment that reads `invoice.subscription`, the run read the version the row's key picked, not the one valid on
  the date, and `fluxsim verify` failed it. `fluxsim plan` also refused such a read of a tracked column (`FLX-6106`) and
  asked for the entry the bundle had. This closes the known issue of 0.20.0, and the `check` it advised is no longer
  needed. A new plan with such a read gives other rows than 0.20.0 and says `linkedRows: "named"`; a recorded
  plan without the key replays the rows it was made with (ADR 0017).
